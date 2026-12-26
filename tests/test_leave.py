"""Step 3: leave types, balances, requests, approvals and the link to attendance."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from unittest import mock

import pytest
from django.test import TestCase

from apps.approvals import services as approvals
from apps.approvals.models import ApprovalChain, ApprovalStep
from apps.configuration.services import set_value
from apps.core.exceptions import InvalidInput, NotAllowed
from apps.employees.services import create_employee
from apps.features.services import set_feature
from apps.leave import services
from apps.leave.models import LeaveRequest, LeaveType
from apps.permissions.models import Role
from apps.tenants import context
from tests.conftest import add_member, csv_upload

TODAY = date(2026, 3, 2)  # a Monday; tests run "on" this date


@pytest.fixture(autouse=True)
def _today():
    with mock.patch("django.utils.timezone.localdate", return_value=TODAY):
        yield


@pytest.fixture
def leave_co(company_a):
    company, owner = company_a
    with context.tenant_context(company):
        set_feature("leave", True)
        services.seed_starter_types(by=owner)
        employee = create_employee(first_name="Ada", last_name="Obi", gender="female",
                                   hire_date=date(2025, 1, 6), user=None)
    return company, owner, employee


def _auto_approve(company, owner):
    with context.tenant_context(company):
        set_value("approvals.auto_approve_without_chain", True, by=owner)


def test_counting_skips_rest_days_and_uses_calendar_days_for_maternity(leave_co):
    company, _, emp = leave_co
    with context.tenant_context(company):
        annual = LeaveType.objects.get(code="annual")
        maternity = LeaveType.objects.get(code="maternity")
        # Mon 2 Mar to Sun 15 Mar 2026: 10 working days, 14 calendar days
        assert services.count_days(emp, annual, date(2026, 3, 2), date(2026, 3, 15)) == 10
        assert services.count_days(emp, maternity, date(2026, 3, 2), date(2026, 3, 15)) == 14
        assert services.count_days(emp, annual, date(2026, 3, 4), date(2026, 3, 4),
                                   half_day=True) == Decimal("0.5")


def test_balance_accrual_proration_and_carry_forward(company_a):
    company, owner = company_a
    with context.tenant_context(company):
        set_feature("leave", True)
        annual = LeaveType.objects.create(code="annual", name="Annual",
                                          entitlement_days=Decimal("24"),
                                          carry_forward_max=Decimal("5"))
        monthly = LeaveType.objects.create(code="earned", name="Earned",
                                           entitlement_days=Decimal("12"), accrual="monthly")
        veteran = create_employee(first_name="V", last_name="V", hire_date=date(2020, 1, 1))
        joiner = create_employee(first_name="J", last_name="J", hire_date=date(2026, 7, 1))
        b = services.balance(veteran, annual)
        # 24 this year + 5 carried (24 unused last year, capped at 5)
        assert (b.entitlement, b.carried_forward, b.available) == (24, 5, 29)
        # monthly accrual: Jan, Feb, Mar earned by 2 March
        assert services.balance(veteran, monthly).entitlement == Decimal("3.00")
        # a July joiner gets half of the upfront entitlement for the year
        assert services.entitled(joiner, annual, 2026, as_of=date(2026, 12, 31)) == 12
        services.adjust_balance(veteran, annual, Decimal("-2"), by=owner, note="Correction")
        assert services.balance(veteran, annual).available == 27


def test_group_and_employee_entitlement_overrides(company_a):
    company, _ = company_a
    with context.tenant_context(company):
        set_feature("leave", True)
        annual = LeaveType.objects.create(code="annual", name="Annual",
                                          entitlement_days=Decimal("15"),
                                          carry_forward_max=Decimal("0"))
        site = create_employee(first_name="S", last_name="S", hire_date=date(2020, 1, 1),
                               assignment={"pay_group": "senior"})
        annual.entitlements.create(scope="group", scope_ref="pay_group:senior", days=20,
                                   effective_from=date(2020, 1, 1))
        assert services.balance(site, annual).entitlement == 20
        annual.entitlements.create(scope="employee", scope_ref=str(site.uuid), days=25,
                                   effective_from=date(2020, 1, 1))
        assert services.balance(site, annual).entitlement == 25


def test_rules_are_enforced(leave_co):
    company, owner, emp = leave_co
    _auto_approve(company, owner)
    with context.tenant_context(company):
        annual = LeaveType.objects.get(code="annual")
        sick = LeaveType.objects.get(code="sick")
        paternity = LeaveType.objects.get(code="paternity")
        with pytest.raises(InvalidInput, match="notice"):
            services.request_leave(emp, annual, date(2026, 3, 4), date(2026, 3, 5), by=owner)
        with pytest.raises(InvalidInput, match="document"):
            services.request_leave(emp, sick, date(2026, 3, 3), date(2026, 3, 4), by=owner)
        with pytest.raises(NotAllowed, match="not available"):
            services.request_leave(emp, paternity, date(2026, 4, 6), date(2026, 4, 6),
                                   by=owner)
        with pytest.raises(InvalidInput, match="past"):
            services.request_leave(emp, sick, date(2026, 2, 27), date(2026, 2, 27), by=owner)
        with pytest.raises(NotAllowed, match="Not enough"):
            services.request_leave(emp, annual, date(2026, 4, 1), date(2026, 5, 29), by=owner)
        services.request_leave(emp, annual, date(2026, 4, 6), date(2026, 4, 10), by=owner)
        with pytest.raises(NotAllowed, match="overlap"):
            services.request_leave(emp, sick, date(2026, 4, 8), date(2026, 4, 8), by=owner)
        # HR may record past leave on someone's behalf
        req = services.request_leave(emp, sick, date(2026, 2, 27), date(2026, 2, 27),
                                     by=owner, on_behalf=True)
        assert req.status == "approved" and req.days == 1


def test_no_chain_and_no_auto_approval_is_refused(leave_co):
    company, owner, emp = leave_co
    with context.tenant_context(company):
        with pytest.raises(NotAllowed, match="No approval chain"):
            services.request_leave(emp, LeaveType.objects.get(code="casual"),
                                   date(2026, 3, 3), date(2026, 3, 3), by=owner)
        assert not LeaveRequest.objects.exists()


def test_chain_with_length_rule_and_notification(leave_co, api):
    company, owner, emp = leave_co
    staff, _ = add_member(company, "ada@example.com", ["Employee"])
    lead_user, _ = add_member(company, "lead@example.com", ["Supervisor"])
    hr, _ = add_member(company, "hr@example.com", ["HR Admin"])
    with context.tenant_context(company):
        lead = create_employee(first_name="Lead", last_name="L", user=lead_user,
                               hire_date=date(2024, 1, 1))
        emp.user, emp.email = staff, "ada@example.com"
        emp.save()
        from apps.employees.services import change_assignment

        change_assignment(emp, effective_from=emp.hire_date, supervisor=lead)
        chain = ApprovalChain.objects.create(request_type="leave", name="Leave",
                                             effective_from=date(2026, 1, 1))
        ApprovalStep.objects.create(chain=chain, order=1, approver_type="supervisor")
        ApprovalStep.objects.create(chain=chain, order=2, approver_type="role",
                                    role=Role.objects.get(name="HR Admin"),
                                    min_amount=Decimal("5.01"))
    c = api(staff, company)
    r = c.post("/api/v1/leave-requests/", {"leave_type": "casual", "start_date": "2026-03-03",
                                           "end_date": "2026-03-03"}, format="json")
    assert r.status_code == 201, r.content
    assert r.json()["status"] == "pending" and r.json()["days"] == "1.00"
    bal = {b["leave_type"]: b for b in c.get("/api/v1/leave-balances/").json()["balances"]}
    assert bal["casual"]["pending"] == "1.00" and bal["casual"]["available"] == "2.00"

    with context.tenant_context(company):
        req = approvals.waiting_for(lead_user)[0]
        assert req.step_orders == [1]  # one day: supervisor only
        with TestCase.captureOnCommitCallbacks(execute=True):
            approvals.decide(req, by=lead_user, approve=True)
        lr = LeaveRequest.objects.get(uuid=r.json()["uuid"])
        assert lr.status == "approved"
        from apps.notifications.models import Notification

        assert Notification.objects.filter(event="leave_decision").exists()

    r = c.post("/api/v1/leave-requests/", {"leave_type": "annual", "start_date": "2026-03-16",
                                           "end_date": "2026-03-23"}, format="json")
    assert r.status_code == 201, r.content
    with context.tenant_context(company):
        req = approvals.waiting_for(lead_user)[0]
        assert req.step_orders == [1, 2]  # six days: HR too
    # an employee cannot record leave for someone else
    r = c.post("/api/v1/leave-requests/", {"employee": str(lead.uuid), "leave_type": "casual",
                                           "start_date": "2026-03-04",
                                           "end_date": "2026-03-04"}, format="json")
    assert r.status_code == 403
    # and sees only their own requests and balances
    assert {x["employee_name"] for x in c.get("/api/v1/leave-requests/").json()["results"]} \
        == {"Ada Obi"}
    assert c.get(f"/api/v1/leave-balances/?employee={lead.uuid}").status_code == 404


def test_cancelling(leave_co, api):
    company, owner, emp = leave_co
    _auto_approve(company, owner)
    staff, _ = add_member(company, "ada@example.com", ["Employee"])
    with context.tenant_context(company):
        emp.user = staff
        emp.save()
        future = services.request_leave(emp, LeaveType.objects.get(code="casual"),
                                        date(2026, 3, 10), date(2026, 3, 10), by=staff)
        started = services.request_leave(emp, LeaveType.objects.get(code="casual"),
                                         date(2026, 3, 2), date(2026, 3, 2), by=owner,
                                         on_behalf=True)
    c = api(staff, company)
    assert c.post(f"/api/v1/leave-requests/{future.uuid}/cancel/").json()["status"] == \
        "cancelled"
    assert c.post(f"/api/v1/leave-requests/{started.uuid}/cancel/").status_code == 403
    assert api(owner, company).post(
        f"/api/v1/leave-requests/{started.uuid}/cancel/").json()["status"] == "cancelled"


def test_templates_for_types_and_opening_balances(leave_co):
    company, owner, emp = leave_co
    from apps.imports import services as imports

    with context.tenant_context(company):
        batch = imports.preview("leave_types", csv_upload(
            "t.csv", "code,name,entitlement_days,pay_percentage,eligible_genders\n"
                     "study,Study leave,5,50,\nbad,Bad,1,150,\n"), by=owner)
        assert len(batch.accepted) == 1 and "pay_percentage" in batch.rejected[0]["errors"]
        imports.commit(batch, by=owner)
        assert LeaveType.objects.get(code="study").pay_percentage == 50
        batch = imports.preview("leave_balances", csv_upload(
            "b.csv", "employee_number,leave_type,days,note\n"
                     f"{emp.employee_number},annual,4.5,From old system\n"
                     "NOPE,annual,1,x\n"), by=owner)
        assert len(batch.accepted) == 1
        imports.commit(batch, by=owner)
        assert services.balance(emp, LeaveType.objects.get(code="annual")).adjustments == \
            Decimal("4.5")


def test_leave_switched_off_hides_everything(leave_co, api):
    company, owner, _ = leave_co
    with context.tenant_context(company):
        set_feature("leave", False)
    assert api(owner, company).get("/api/v1/leave-types/").status_code == 403


def test_approved_leave_fills_attendance(leave_co):
    """A sick day with no punches is 'on leave' with its pay share, not 'absent'."""
    company, owner, emp = leave_co
    _auto_approve(company, owner)
    from fingerprint_attendance import services as fpa
    from fingerprint_attendance.services.attendance import get_processor

    from apps.attendance.models import AttendanceIdentity

    with context.tenant_context(company):
        set_feature("attendance", True)
        enrollee = fpa.create_enrollee(AttendanceIdentity.all_objects.get(employee=emp))
        half_pay = LeaveType.objects.create(code="sick_half", name="Sick (half pay)",
                                            entitlement_days=Decimal("10"),
                                            pay_percentage=Decimal("50"))
        unpaid = LeaveType.objects.get(code="unpaid")
        services.request_leave(emp, half_pay, date(2026, 2, 25), date(2026, 2, 25), by=owner,
                               on_behalf=True)
        services.request_leave(emp, unpaid, date(2026, 2, 26), date(2026, 2, 26), by=owner,
                               on_behalf=True)
        days = get_processor().process_days(
            enrollee, [date(2026, 2, 24), date(2026, 2, 25), date(2026, 2, 26)],
            create_empty=True)
    by_date = {d.work_date: d for d in days}
    assert by_date[date(2026, 2, 24)].status == "absent"
    sick = by_date[date(2026, 2, 25)]
    assert (sick.absence_type, sick.credit) == ("sick_half", Decimal("0.50"))
    assert sick.status != "absent"
    off = by_date[date(2026, 2, 26)]
    assert (off.absence_type, off.credit, off.is_paid) == ("unpaid", Decimal("0.00"), False)
