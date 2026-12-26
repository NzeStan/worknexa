"""Step 6: confidential grievances."""

from __future__ import annotations

from datetime import date

import pytest
from django.test import TestCase

from apps.audit.models import AuditLog
from apps.configuration.services import set_value
from apps.employees.services import create_employee
from apps.features.services import set_feature
from apps.grievances import services
from apps.grievances.models import Grievance, GrievanceCategory
from apps.notifications.models import Notification
from apps.tenants import context
from tests.conftest import add_member


@pytest.fixture
def setup(company_a):
    company, owner = company_a
    staff, _ = add_member(company, "ada@example.com", ["Employee"])
    hr, _ = add_member(company, "hr@example.com", ["HR Admin"])
    with context.tenant_context(company):
        set_feature("portal", True)
        set_feature("portal.grievances", True)
        services.seed_categories(by=owner)
        create_employee(employee_number="E1", first_name="Ada", last_name="Obi",
                        email="ada@example.com", user=staff, hire_date=date(2025, 1, 1))
        pay = GrievanceCategory.objects.get(name="Pay and benefits")
    return company, owner, staff, hr, pay


def test_named_grievance_from_raising_to_closing(setup, api):
    company, owner, staff, hr, pay = setup
    me, handler = api(staff, company), api(hr, company)
    cats = me.get("/api/v1/grievance-categories/").json()
    assert {"uuid", "name", "description"} == set(cats[0])  # no handler details for staff
    with TestCase.captureOnCommitCallbacks(execute=True):
        r = me.post("/api/v1/grievances/", {
            "category": str(pay.uuid), "subject": "Overtime missing",
            "description": "My March overtime was not paid at all."}, format="json")
    assert r.status_code == 201, r.content
    case = r.json()
    assert case["case_number"].startswith("GRV-") and "access_key" not in case
    with context.tenant_context(company):
        assert Notification.objects.filter(event="grievance_new", user=hr).exists()
        assert not Notification.objects.filter(event="grievance_new", user=staff).exists()

    listing = handler.get("/api/v1/grievance-cases/").json()["results"]
    assert [x["reporter"] for x in listing] == ["Ada Obi"]
    assert me.get("/api/v1/grievance-cases/").status_code == 403
    uuid = listing[0]["uuid"]
    handler.post(f"/api/v1/grievance-cases/{uuid}/reply/",
                 {"body": "Checking with payroll.", "internal": True}, format="json")
    handler.post(f"/api/v1/grievance-cases/{uuid}/reply/",
                 {"body": "We found it; it will be paid as arrears."}, format="json")
    mine = me.get(f"/api/v1/grievances/{case['uuid']}/").json()
    assert [m["body"] for m in mine["messages"]] == ["We found it; it will be paid as arrears."]
    assert mine["messages"][0]["author"] == "HR" and mine["status"] == "in_review"
    r = handler.post(f"/api/v1/grievance-cases/{uuid}/update/", {"status": "resolved"},
                     format="json")
    assert r.status_code == 400  # a resolution must be written
    r = handler.post(f"/api/v1/grievance-cases/{uuid}/update/",
                     {"status": "resolved", "resolution": "Paid in April payroll",
                      "assigned_to": "hr@example.com"}, format="json")
    assert r.json()["status"] == "resolved" and r.json()["assigned_to"] == "hr@example.com"
    with context.tenant_context(company):
        assert Notification.objects.filter(event="grievance_update", user=staff).exists()
    assert me.post(f"/api/v1/grievances/{case['uuid']}/confirm/").json()["status"] == "closed"
    with context.tenant_context(company):
        g = Grievance.objects.get()
        assert g.subject == "Overtime missing"  # readable through the app ...
        from django.db import connection

        with connection.cursor() as cur:
            cur.execute("SELECT description FROM grievances_grievance WHERE id = %s", [g.pk])
            assert "overtime" not in cur.fetchone()[0].lower()  # ... encrypted in the database


def test_anonymous_grievances_store_no_identity(setup, api):
    company, owner, staff, hr, pay = setup
    me = api(staff, company)
    r = me.post("/api/v1/grievances/", {
        "category": str(pay.uuid), "subject": "Supervisor takes cuts",
        "description": "The site supervisor deducts money from our daily pay.",
        "anonymous": True}, format="json")
    assert r.status_code == 201
    case, key = r.json()["case_number"], r.json()["access_key"]
    with context.tenant_context(company):
        g = Grievance.objects.get(case_number=case)
        assert g.reporter is None and g.access_key_hash and key not in g.access_key_hash
        assert set(AuditLog.objects.filter(target_id=str(g.uuid)).values_list(
            "actor", flat=True)) == {None}
    assert me.get("/api/v1/grievances/").json() == []  # not linked to Ada at all
    cases = api(hr, company).get("/api/v1/grievance-cases/").json()["results"]
    assert cases[0]["reporter"] == "Anonymous"
    api(hr, company).post(f"/api/v1/grievance-cases/{cases[0]['uuid']}/reply/",
                          {"body": "Can you say which site?"}, format="json")
    with context.tenant_context(company):
        assert not Notification.objects.filter(event="grievance_update").exists()
    bad = me.post("/api/v1/grievances/anonymous/", {"case_number": case, "access_key": "x"},
                  format="json")
    assert bad.status_code == 403
    r = me.post("/api/v1/grievances/anonymous/", {"case_number": case, "access_key": key,
                                                  "action": "reply", "body": "Bonny site"},
                format="json")
    assert [m["author"] for m in r.json()["messages"]] == ["HR", "You"]
    with context.tenant_context(company):
        assert g.messages.get(from_reporter=True).author is None
        set_value("grievances.allow_anonymous", False, by=owner)
    r = me.post("/api/v1/grievances/", {"category": str(pay.uuid), "subject": "x",
                                        "description": "Something else happened here.",
                                        "anonymous": True}, format="json")
    assert r.status_code == 409


def test_only_named_handlers_and_never_the_person_it_is_about(setup, api):
    company, owner, staff, hr, pay = setup
    hr2, _ = add_member(company, "hr2@example.com", ["HR Admin"])
    with context.tenant_context(company):
        hr2_emp = create_employee(employee_number="H2", first_name="Hauwa", last_name="B",
                                  user=hr2, hire_date=date(2024, 1, 1))
        pay.handler_users.set([hr2])
    me = api(staff, company)
    r = me.post("/api/v1/grievances/", {"category": str(pay.uuid), "subject": "Pay",
                                        "description": "My allowance is wrong this month."},
                format="json")
    assert r.status_code == 201
    assert api(hr, company).get("/api/v1/grievance-cases/").json()["results"] == []
    assert len(api(hr2, company).get("/api/v1/grievance-cases/").json()["results"]) == 1
    assert api(owner, company).get("/api/v1/grievance-cases/").json()["results"] == []

    # about the category's only handler: everyone else who handles grievances gets it
    r = me.post("/api/v1/grievances/", {"category": str(pay.uuid), "subject": "Hauwa",
                                        "description": "Hauwa changed my pay without reason.",
                                        "about_employee": str(hr2_emp.uuid)}, format="json")
    about = r.json()["case_number"]
    seen = {u: {c["case_number"] for c in api(u, company).get(
        "/api/v1/grievance-cases/").json()["results"]} for u in (hr, hr2, owner)}
    assert about in seen[hr] and about in seen[owner] and about not in seen[hr2]


def test_grievances_switched_off(setup, api):
    company, owner, staff, hr, pay = setup
    with context.tenant_context(company):
        set_feature("portal.grievances", False)
    assert api(staff, company).get("/api/v1/grievances/").status_code == 403
