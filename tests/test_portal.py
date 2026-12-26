"""Step 6: the employee portal, change requests, invitations and SMS/WhatsApp through Termii."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import pytest
from django.test import TestCase, override_settings

from apps.approvals import services as approvals
from apps.approvals.models import ApprovalChain, ApprovalStep
from apps.configuration.services import set_value
from apps.employees.models import BankAccount, CustomFieldDefinition
from apps.employees.services import create_employee
from apps.features.services import set_feature
from apps.notifications import backends
from apps.notifications.models import Notification
from apps.permissions.models import Role
from apps.portal.models import ChangeRequest
from apps.tenants import context
from tests.conftest import add_member


@pytest.fixture
def portal(company_a):
    company, owner = company_a
    staff, _ = add_member(company, "ada@example.com", ["Employee"])
    with context.tenant_context(company):
        set_feature("portal", True)
        emp = create_employee(employee_number="E1", first_name="Ada", last_name="Obi",
                              email="ada@example.com", phone="08030000000", user=staff,
                              hire_date=date(2025, 1, 6))
        BankAccount.objects.create(employee=emp, bank_code="058", bank_name="GTBank",
                                   account_number="0123456789", account_name="ADA OBI")
    return company, owner, staff, emp


def test_overview_shows_only_what_the_company_uses(portal, api):
    company, owner, staff, emp = portal
    c = api(staff, company)
    me = c.get("/api/v1/portal/me/").json()
    assert me["profile"]["employee_number"] == "E1"
    assert me["bank_account"] == {"bank_name": "GTBank", "account": "******6789",
                                  "account_name": "ADA OBI", "verified": False}
    assert "leave" not in me and "payslips" not in me and me["grievances"] is False
    with context.tenant_context(company):
        set_feature("leave", True)
        from apps.leave.services import seed_starter_types

        seed_starter_types(by=owner)
    me = c.get("/api/v1/portal/me/").json()
    assert {b["leave_type"] for b in me["leave"]["balances"]} >= {"annual", "sick"}
    # someone with no employee record gets a clear answer
    assert api(owner, company).get("/api/v1/portal/me/").status_code == 409
    with context.tenant_context(company):
        set_feature("portal", False)
    assert c.get("/api/v1/portal/me/").status_code == 403


def test_my_attendance(portal, api):
    company, owner, staff, emp = portal
    from fingerprint_attendance import services as fpa
    from fingerprint_attendance.models import AttendanceDay

    from apps.attendance.models import AttendanceIdentity

    with context.tenant_context(company):
        set_feature("attendance", True)
        enrollee = fpa.create_enrollee(AttendanceIdentity.all_objects.get(employee=emp))
        for d, status, credit in ((date(2026, 3, 2), "present", "1"),
                                  (date(2026, 3, 3), "absent", "0")):
            AttendanceDay.objects.create(enrollee=enrollee, owner_key=enrollee.owner_key,
                                         work_date=d, status=status, credit=Decimal(credit))
    r = api(staff, company).get("/api/v1/portal/me/attendance/?year=2026&month=3")
    assert r.status_code == 200, r.content
    body = r.json()
    assert body["summary"]["by_status"] == {"present": 1, "absent": 1}
    assert [d["status"] for d in body["days"]] == ["present", "absent"]


def test_profile_changes_follow_company_rules(portal, api):
    company, owner, staff, emp = portal
    c = api(staff, company)
    with context.tenant_context(company):
        CustomFieldDefinition.objects.create(key="next_of_kin", label="Next of kin",
                                             field_type="text", editable_by_employee=True)
    r = c.post("/api/v1/portal/me/change-requests/profile/",
               {"changes": {"email": "new@example.com"}}, format="json")
    assert r.status_code == 409  # not editable by default
    r = c.post("/api/v1/portal/me/change-requests/profile/",
               {"changes": {"phone": "08039999999"}}, format="json")
    assert r.status_code == 409 and "approval chain" in r.content.decode()

    lead, _ = add_member(company, "lead@example.com", ["Supervisor"])
    with context.tenant_context(company):
        boss = create_employee(employee_number="E2", first_name="Lead", last_name="X",
                               user=lead, hire_date=date(2024, 1, 1))
        from apps.employees.services import change_assignment

        change_assignment(emp, effective_from=emp.hire_date, supervisor=boss)
        chain = ApprovalChain.objects.create(request_type="profile_change", name="Profile")
        ApprovalStep.objects.create(chain=chain, order=1, approver_type="supervisor")
    r = c.post("/api/v1/portal/me/change-requests/profile/",
               {"changes": {"phone": "08039999999", "custom:next_of_kin": "Chidi Obi"}},
               format="json")
    assert r.status_code == 201 and r.json()["status"] == "pending", r.content
    assert r.json()["previous"]["phone"] == "08030000000"
    with context.tenant_context(company):
        req = approvals.waiting_for(lead)[0]
        with TestCase.captureOnCommitCallbacks(execute=True):
            approvals.decide(req, by=lead, approve=True)
        emp.refresh_from_db()
        assert emp.phone == "08039999999"
        assert emp.custom_fields["next_of_kin"] == "Chidi Obi"
        assert Notification.objects.filter(event="change_decision").exists()
        # a company can let simple changes apply at once
        set_value("portal.profile_changes_need_approval", False, by=owner)
    r = c.post("/api/v1/portal/me/change-requests/profile/",
               {"changes": {"phone": "08031111111"}}, format="json")
    assert r.json()["status"] == "approved"


def test_bank_changes_always_need_a_person(portal, api):
    company, owner, staff, emp = portal
    c = api(staff, company)
    with context.tenant_context(company):
        set_value("approvals.auto_approve_without_chain", True, by=owner)
    new = {"bank_code": "044", "bank_name": "Access", "account_number": "1234567890",
           "account_name": "ADA OBI"}
    r = c.post("/api/v1/portal/me/change-requests/bank/", new, format="json")
    assert r.status_code == 409 and "approval chain" in r.content.decode()
    assert c.post("/api/v1/portal/me/change-requests/bank/",
                  {**new, "account_number": "123"}, format="json").status_code == 400
    hr, _ = add_member(company, "hr@example.com", ["HR Admin"])
    with context.tenant_context(company):
        chain = ApprovalChain.objects.create(request_type="bank_change", name="Bank")
        ApprovalStep.objects.create(chain=chain, order=1, approver_type="role",
                                    role=Role.objects.get(name="HR Admin"))
    r = c.post("/api/v1/portal/me/change-requests/bank/", new, format="json")
    assert r.status_code == 201, r.content
    assert r.json()["changes"] == {"bank_name": "Access", "account": "******7890"}
    assert "1234567890" not in r.content.decode()
    assert c.post("/api/v1/portal/me/change-requests/bank/", new,
                  format="json").status_code == 409  # one at a time
    with context.tenant_context(company):
        req = approvals.waiting_for(hr)[0]
        with TestCase.captureOnCommitCallbacks(execute=True):
            approvals.decide(req, by=hr, approve=True)
        accounts = {b.account_number: b.is_primary for b in BankAccount.objects.filter(
            employee=emp)}
        assert accounts == {"0123456789": False, "1234567890": True}
        assert Notification.objects.filter(event="bank_details_changed",
                                           channel="email").exists()
        assert ChangeRequest.objects.get(kind="bank").bank_details == ""


def test_invite_employees_to_the_portal(portal, api):
    company, owner, staff, emp = portal
    with context.tenant_context(company):
        create_employee(employee_number="E3", first_name="Bola", last_name="A",
                        email="bola@example.com", hire_date=date(2025, 1, 1))
        create_employee(employee_number="E4", first_name="No", last_name="Email",
                        hire_date=date(2025, 1, 1))
    c = api(owner, company)
    r = c.post("/api/v1/portal/invite-employees/", {}, format="json").json()
    assert r["invited"] == ["E3"]
    assert {"employee": "E4", "reason": "No email address"} in r["skipped"]
    again = c.post("/api/v1/portal/invite-employees/", {}, format="json").json()
    assert again["invited"] == [] and {"employee": "E3", "reason": "Already invited"} in \
        again["skipped"]


@override_settings(TERMII_API_KEY="tk_test", TERMII_SENDER_ID="WorkNexa")
def test_termii_sms_and_whatsapp(portal, monkeypatch):
    company, owner, staff, emp = portal
    sent = []

    def fake(url, payload):
        sent.append((url, json.loads(payload)))
        return 200, b'{"message": "Successfully Sent"}'

    monkeypatch.setattr(backends.TermiiBackend, "transport", staticmethod(fake))
    assert backends.nigerian_msisdn("0803 123 4567") == "2348031234567"
    assert backends.nigerian_msisdn("+2348031234567") == "2348031234567"
    with pytest.raises(ValueError):
        backends.nigerian_msisdn("12345")
    with context.tenant_context(company):
        set_feature("notifications.sms", True)
        set_value("notifications.sms_sender_name", "AcmeHR", by=owner)
        n = Notification.objects.create(event="payslip_ready", channel="sms",
                                        address="08031234567", body="Your payslip is ready")
        backends.TermiiBackend().send(n)
        backends.TermiiWhatsAppBackend().send(n)
    assert sent[0][0] == "https://api.ng.termii.com/api/sms/send"
    assert sent[0][1] == {"api_key": "tk_test", "to": "2348031234567", "from": "AcmeHR",
                          "sms": "Your payslip is ready", "type": "plain", "channel": "dnd"}
    assert sent[1][1]["channel"] == "whatsapp"

    monkeypatch.setattr(backends.TermiiBackend, "transport",
                        staticmethod(lambda url, payload: (401, b"invalid key")))
    with context.tenant_context(company):
        from apps.notifications.services import deliver_now

        n2 = Notification.objects.create(event="payslip_ready", channel="sms",
                                         address="08031234567", body="x")
        with override_settings(NOTIFICATION_BACKENDS={
                "sms": "apps.notifications.backends.TermiiBackend"}):
            deliver_now(n2)
        n2.refresh_from_db()
        assert n2.status == "failed" and "401" in n2.error
