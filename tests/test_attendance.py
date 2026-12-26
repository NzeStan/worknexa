"""Step 2: the attendance engine inside WorkNexa (devices, people, days, adjustments)."""

from __future__ import annotations

from datetime import date, datetime

import pytest
from django.test import Client
from fingerprint_attendance.models import AttendanceAdjustment, AttendanceDay, Device
from fingerprint_attendance.testing import ADMSDeviceSimulator

from apps.approvals import services as approvals
from apps.approvals.models import ApprovalChain, ApprovalStep
from apps.attendance.integration import WorkNexaOwnerResolver, policy_group
from apps.attendance.models import AttendanceIdentity
from apps.employees.services import create_employee
from apps.features.services import set_feature
from apps.permissions.models import Role
from apps.tenants import context
from tests.conftest import add_member

API = "/api/attendance/v1"
WORK_DAY = date(2026, 12, 1)  # a Tuesday


def _switch_on(company, *keys):
    with context.tenant_context(company):
        for key in ("attendance", *keys):
            set_feature(key, True)


@pytest.fixture
def setup(company_a, company_b, api):
    """Two companies with attendance on, each with an employee numbered EMP-00001."""
    people = {}
    for company, _owner in (company_a, company_b):
        _switch_on(company, "attendance.fingerprint", "attendance.adjustments")
        with context.tenant_context(company):
            people[company.pk] = create_employee(first_name="Ada", last_name=company.name,
                                                 hire_date=date(2026, 1, 5),
                                                 assignment={"pay_group": "daily-site"})
    return company_a, company_b, people


def test_identity_mirrors_employee(setup):
    (a, _), _, people = setup
    employee = people[a.pk]
    identity = AttendanceIdentity.all_objects.get(employee=employee)
    assert identity.employee_number == "EMP-00001"
    assert identity.company_id == a.pk
    with context.tenant_context(a):
        employee.status = employee.Status.EXITED
        employee.save()
    identity.refresh_from_db()
    assert identity.is_active is False


def test_devices_belong_only_to_the_company_that_claimed_them(setup, api):
    (a, owner_a), (b, owner_b), _ = setup
    resolver = WorkNexaOwnerResolver()
    assert resolver.for_device("ZK0001") is None  # unknown: stays pending

    r = api(owner_a, a).post("/api/v1/attendance/device-claims/",
                             {"serial_number": "zk0001", "label": "Gate"}, format="json")
    assert r.status_code == 201, r.content
    assert resolver.for_device("ZK0001") == str(a.uuid)
    r = api(owner_b, b).post("/api/v1/attendance/device-claims/",
                             {"serial_number": "ZK0001"}, format="json")
    assert r.status_code == 409

    ADMSDeviceSimulator(Client(), serial="ZK0001").handshake()
    device = Device.objects.get(serial_number="ZK0001")
    assert device.owner_key == str(a.uuid)
    assert api(owner_b, b).get(f"{API}/devices/").json()["results"] == []
    assert len(api(owner_a, a).get(f"{API}/devices/").json()["results"]) == 1


def test_full_day_from_device_punches(setup, api):
    (a, owner_a), (b, owner_b), people = setup
    ca, cb = api(owner_a, a), api(owner_b, b)
    ca.post("/api/v1/attendance/device-claims/", {"serial_number": "ZK0002"}, format="json")
    sim = ADMSDeviceSimulator(Client(), serial="ZK0002")
    sim.handshake()
    device_id = ca.get(f"{API}/devices/").json()["results"][0]["id"]
    r = ca.post(f"{API}/devices/{device_id}/approve/")
    assert r.status_code == 200, r.content

    # Same employee number in both companies: each resolves to its own person.
    r = ca.post(f"{API}/enrollees/", {"employee": "EMP-00001"}, format="json")
    assert r.status_code == 201, r.content
    pin = r.json()["device_pin"]
    r = cb.post(f"{API}/enrollees/", {"employee": "EMP-00001"}, format="json")
    assert r.status_code == 201, r.content
    assert cb.get(f"{API}/enrollees/").json()["results"][0]["employee_name"].endswith("Beta Ltd")

    sim.punch(pin, datetime(2026, 12, 1, 7, 55))
    sim.punch(pin, datetime(2026, 12, 1, 17, 5))
    sim.upload_pending()

    days = ca.get(f"{API}/attendance-days/?date={WORK_DAY}").json()["results"]
    assert len(days) == 1
    day = days[0]
    assert (day["status"], day["credit"], day["worked_minutes"], day["origin"]) == (
        "present", "1.00", 550, "punch")
    assert day["owner_key"] == str(a.uuid)
    assert cb.get(f"{API}/attendance-days/").json()["results"] == []
    assert AttendanceDay.objects.filter(owner_key=str(b.uuid)).count() == 0

    # The company's own rule for daily-paid site workers: 1.0 for 8 hours, 0.5 for 4 hours.
    r = ca.post(f"{API}/attendance-policies/", {
        "name": "Daily-paid site", "scope": "group", "target": "pay_group:daily-site",
        "effective_from": "2026-11-01",
        "credit_rules": [{"credit": "1.0", "min_worked_minutes": 480},
                         {"credit": "0.5", "min_worked_minutes": 240}]}, format="json")
    assert r.status_code == 201, r.content
    sim.punch(pin, datetime(2026, 12, 2, 8, 0))
    sim.punch(pin, datetime(2026, 12, 2, 12, 30))
    sim.upload_pending()
    short = ca.get(f"{API}/attendance-days/?date=2026-12-02").json()["results"][0]
    assert short["credit"] == "0.50"
    assert short["policy_version"]


def test_feature_switches_and_roles_gate_the_api(setup, api):
    (a, owner_a), _, _ = setup
    c = api(owner_a, a)
    assert c.get(f"{API}/devices/").status_code == 200
    with context.tenant_context(a):
        set_feature("attendance.fingerprint", False)
    assert c.get(f"{API}/devices/").status_code == 403          # fingerprint off
    assert c.get(f"{API}/attendance-days/").status_code == 200  # attendance still on
    with context.tenant_context(a):
        set_feature("attendance.adjustments", False)
        set_feature("attendance", False)
    assert c.get(f"{API}/attendance-days/").status_code == 403

    _switch_on(a, "attendance.fingerprint")
    staff, _ = add_member(a, "staff@example.com", ["Employee"])
    assert api(staff, a).get(f"{API}/attendance-days/").status_code == 403
    payroll, _ = add_member(a, "payroll@example.com", ["Payroll Admin"])
    assert api(payroll, a).get(f"{API}/attendance-days/").status_code == 200
    assert api(payroll, a).post(f"{API}/attendance-policies/", {"name": "x"},
                                format="json").status_code == 403


def _adjust(client):
    enrollee = client.post(f"{API}/enrollees/", {"employee": "EMP-00001"}, format="json")
    assert enrollee.status_code == 201, enrollee.content
    r = client.post(f"{API}/attendance-adjustments/", {
        "enrollee": enrollee.json()["id"], "start_date": str(WORK_DAY),
        "adjustment_type": "sick", "reason": "Malaria, doctor's note"}, format="json")
    assert r.status_code == 201, r.content
    return r.json()["id"]


def test_adjustment_approved_directly_by_permission(setup, api):
    (a, owner_a), _, _ = setup
    hr, _ = add_member(a, "hr@example.com", ["HR Admin"])
    adj_id = _adjust(api(hr, a))
    # nobody approves their own request
    assert api(hr, a).post(f"{API}/attendance-adjustments/{adj_id}/approve/").status_code in (
        400, 403, 409)
    r = api(owner_a, a).post(f"{API}/attendance-adjustments/{adj_id}/approve/",
                             {"note": "ok"}, format="json")
    assert r.status_code == 200, r.content
    assert AttendanceAdjustment.objects.get(uuid=adj_id).status == "approved"


def test_adjustment_follows_the_company_approval_chain(setup, api):
    (a, owner_a), _, _ = setup
    hr, _ = add_member(a, "hr@example.com", ["HR Admin"])
    finance, _ = add_member(a, "fin@example.com", ["Finance Approver"])
    with context.tenant_context(a):
        chain = ApprovalChain.objects.create(request_type="attendance_adjustment",
                                             name="Adjustments")
        ApprovalStep.objects.create(chain=chain, order=1, approver_type="role",
                                    role=Role.objects.get(name="Finance Approver"))
    from django.test import TestCase

    with TestCase.captureOnCommitCallbacks(execute=True):  # the package submits on commit
        adj_id = _adjust(api(hr, a))
    adjustment = AttendanceAdjustment.objects.get(uuid=adj_id)
    # with a chain, the direct route is closed even for the owner
    r = api(owner_a, a).post(f"{API}/attendance-adjustments/{adj_id}/approve/")
    assert r.status_code in (400, 403, 409)
    with context.tenant_context(a):
        request = approvals.waiting_for(finance)[0]
        assert request.request_type == "attendance_adjustment"
        assert "Sick" in request.title

    with TestCase.captureOnCommitCallbacks(execute=True):
        with context.tenant_context(a):
            approvals.decide(request, by=finance, approve=True, note="Seen the note")
    adjustment.refresh_from_db()
    assert adjustment.status == "approved"


def test_policy_group_comes_from_the_job_record(setup):
    (a, _), _, people = setup
    from fingerprint_attendance import services as fpa

    identity = AttendanceIdentity.all_objects.get(employee=people[a.pk])
    with context.tenant_context(a):
        enrollee = fpa.create_enrollee(identity)
    assert policy_group(enrollee, WORK_DAY) == "pay_group:daily-site"
