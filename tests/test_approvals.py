from decimal import Decimal

import pytest

from apps.approvals import services
from apps.approvals.models import ApprovalChain, ApprovalRequest, ApprovalStep
from apps.configuration.services import set_value
from apps.core.exceptions import InvalidInput, NotAllowed, PermissionRequired
from apps.employees.services import create_employee
from apps.organisation.models import Department
from apps.permissions.models import Role
from apps.tenants import context
from tests.conftest import add_member


def _chain(company, *, finance_over=None):
    with context.tenant_context(company):
        chain = ApprovalChain.objects.create(request_type="leave", name="Leave approval")
        ApprovalStep.objects.create(chain=chain, order=1, approver_type="supervisor")
        ApprovalStep.objects.create(chain=chain, order=2, approver_type="role",
                                    role=Role.objects.get(name="HR Admin"),
                                    min_amount=finance_over)
    return chain


def _people(company):
    lead_user, _ = add_member(company, "lead@example.com", ["Employee"])
    worker_user, _ = add_member(company, "worker@example.com", ["Employee"])
    hr_user, _ = add_member(company, "hr@example.com", ["HR Admin"])
    with context.tenant_context(company):
        dept = Department.objects.create(code="OPS", name="Ops")
        lead = create_employee(first_name="L", last_name="L", user=lead_user,
                               assignment={"department": dept})
        worker = create_employee(first_name="W", last_name="W", user=worker_user,
                                 assignment={"department": dept, "supervisor": lead})
    return lead_user, worker_user, hr_user, worker


def test_two_step_chain(company_a):
    company, owner = company_a
    _chain(company)
    lead_user, worker_user, hr_user, worker = _people(company)
    with context.tenant_context(company):
        req = services.submit(worker, "leave", by=worker_user, title="Annual leave")
        assert req.current_step == 1
        with pytest.raises(PermissionRequired):
            services.decide(req, by=hr_user, approve=True)  # not step 1's approver
        with pytest.raises(PermissionRequired):
            services.decide(req, by=worker_user, approve=True)  # own request
        assert services.waiting_for(lead_user) == [req]
        req = services.decide(req, by=lead_user, approve=True)
        assert req.current_step == 2 and req.status == "pending"
        req = services.decide(req, by=hr_user, approve=True, note="ok")
        assert req.status == ApprovalRequest.Status.APPROVED
        assert [a.action for a in req.actions.all()] == ["approve", "approve"]


def test_amount_conditions_skip_steps_and_reject_needs_reason(company_a):
    company, _ = company_a
    _chain(company, finance_over=Decimal("100000"))
    lead_user, worker_user, _, worker = _people(company)
    with context.tenant_context(company):
        small = services.submit(worker, "leave", by=worker_user, amount=Decimal("5000"))
        assert small.step_orders == [1]
        with pytest.raises(InvalidInput):
            services.decide(small, by=lead_user, approve=False)
        small = services.decide(small, by=lead_user, approve=False, note="Busy week")
        assert small.status == "rejected"
        big = services.submit(worker, "leave", by=worker_user, amount=Decimal("250000"))
        assert big.step_orders == [1, 2]


def test_no_chain_is_the_companys_choice(company_a):
    company, owner = company_a
    _, worker_user, _, worker = _people(company)
    with context.tenant_context(company):
        with pytest.raises(NotAllowed, match="No approval chain"):
            services.submit(worker, "overtime", by=worker_user)
        set_value("approvals.auto_approve_without_chain", True, by=owner)
        req = services.submit(worker, "overtime", by=worker_user)
        assert req.status == "approved"


def test_chain_api(company_a, api):
    company, owner = company_a
    c = api(owner, company)
    hr = c.get("/api/v1/roles/?limit=100").json()["results"]
    hr_uuid = next(r["uuid"] for r in hr if r["name"] == "HR Admin")
    r = c.post("/api/v1/approval-chains/", {
        "request_type": "leave", "name": "Leave",
        "steps": [{"order": 1, "approver_type": "supervisor"},
                  {"order": 2, "approver_type": "role", "role": hr_uuid}]}, format="json")
    assert r.status_code == 201, r.content
    assert len(r.json()["steps"]) == 2
    r = c.post("/api/v1/approval-chains/", {"request_type": "leave", "name": "Bad",
                                            "steps": [{"order": 1, "approver_type": "role"}]},
               format="json")
    assert r.status_code == 400


def test_approval_request_api(company_a, api):
    company, owner = company_a
    _chain(company)
    lead_user, worker_user, hr_user, worker = _people(company)
    with context.tenant_context(company):
        req = services.submit(worker, "leave", by=worker_user, title="Leave")
    lead = api(lead_user, company)
    waiting = lead.get("/api/v1/approval-requests/?view=waiting").json()["results"]
    assert [w["uuid"] for w in waiting] == [str(req.uuid)]
    r = lead.post(f"/api/v1/approval-requests/{req.uuid}/approve/", {"note": "fine"},
                  format="json")
    assert r.status_code == 200 and r.json()["current_step"] == 2
    r = api(worker_user, company).post(f"/api/v1/approval-requests/{req.uuid}/approve/")
    assert r.status_code == 403
    r = api(hr_user, company).post(f"/api/v1/approval-requests/{req.uuid}/approve/")
    assert r.json()["status"] == "approved"
    import uuid

    assert lead.post(f"/api/v1/approval-requests/{uuid.uuid4()}/approve/").status_code == 404
